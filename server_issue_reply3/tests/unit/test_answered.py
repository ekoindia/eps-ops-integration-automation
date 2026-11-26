"""Do not draft on a thread a person has already handled."""

from __future__ import annotations

from app.domain.models import Attachment, Message, Thread
from app.emailing.filesystem import FilesystemProvider
from app.emailing.mime import parse_rfc822
from app.pipeline.answered import check
from app.pipeline.orchestrator import Orchestrator

TICKET = (
    "curl -X GET 'https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced' "
    "--data '{\"user_code\":\"12345678\"}'"
)


def thread(*messages: Message) -> Thread:
    return Thread(thread_id="t", subject="PAN failing", messages=messages)


def partner(body: str = TICKET, **kwargs) -> Message:
    return Message(message_id="p", body=body, sender="partner@example.com", **kwargs)


def support(body: str = "We are looking into it.", **kwargs) -> Message:
    return Message(
        message_id="s", body=body, sender="Eko <eps.support@eko.co.in>", outbound=True, **kwargs
    )


# -- the rule ---------------------------------------------------------------
def test_an_unanswered_thread_is_open():
    assert not check(thread(partner())).already


def test_a_thread_answered_last_by_us_is_handled():
    result = check(thread(partner(), support()))
    assert result.already
    assert "already answered" in result.reason


def test_our_holding_reply_is_not_an_answer():
    """Rack, 1a1255a6502d418b: after "we will get back to you" every run skipped the
    thread as already answered, so nobody ever got back to the partner."""
    holding = support(body="We have received your email.")
    assert check(thread(partner(), holding)).already
    assert not check(thread(partner(), holding), not_answers=frozenset({"s"})).already


def test_a_real_reply_after_the_holding_reply_still_counts():
    holding = support(body="We have received your email.")
    answer = Message(
        message_id="a", body="Use GET.", sender="Eko <eps.support@eko.co.in>", outbound=True
    )
    result = check(thread(partner(), holding, answer), not_answers=frozenset({"s"}))
    assert result.already and result.replied_by == ("a",)


def test_a_partner_follow_up_reopens_the_thread():
    """Our reply is no longer the newest message, so there is something to answer."""
    assert not check(thread(partner(), support(), partner(body="still failing"))).already


def test_an_existing_draft_stops_a_second_one():
    result = check(thread(partner(), support(body="half-written", is_draft=True)))
    assert result.already
    assert "draft already exists" in result.reason


def test_a_draft_anywhere_in_the_thread_counts():
    """Drafts can sort oddly; position must not matter."""
    assert check(
        thread(support(body="draft", is_draft=True), partner(body="still failing"))
    ).already


def test_an_empty_trailing_message_does_not_decide_it():
    assert not check(thread(partner(), Message(message_id="x", body="   "))).already


def test_an_empty_thread_is_open():
    assert not check(Thread(thread_id="t", messages=())).already


def test_a_message_with_only_an_attachment_still_counts():
    shot = Attachment(attachment_id="a", filename="s.png")
    assert not check(thread(support(), partner(body="", attachments=(shot,)))).already


# -- a colleague replying from their own address ----------------------------
def test_a_reply_from_a_colleague_counts_as_ours():
    """"Someone else already replied" usually means a person, from their own
    address -- not the shared support mailbox."""
    raw = (
        b"From: Ankit <ankit.pillai.intern@eko.co.in>\nSubject: Re: PAN failing\n"
        b"Content-Type: text/plain\n\nI have replied to the partner directly.\n"
    )
    message, _ = parse_rfc822(raw, "m1", our_addresses={"eps.support@eko.co.in"})
    assert message.outbound
    assert check(thread(partner(), message)).already


def test_a_partner_on_another_domain_is_not_ours():
    raw = (
        b"From: partner@somebank.com\nSubject: PAN failing\n"
        b"Content-Type: text/plain\n\nstill failing\n"
    )
    message, _ = parse_rfc822(raw, "m1", our_addresses={"eps.support@eko.co.in"})
    assert not message.outbound


def test_a_lookalike_domain_is_not_ours():
    raw = (
        b"From: someone@not-eko.co.in.attacker.test\nSubject: x\n"
        b"Content-Type: text/plain\n\nhello\n"
    )
    message, _ = parse_rfc822(raw, "m1", our_addresses={"eps.support@eko.co.in"})
    assert not message.outbound


# -- through the pipeline ---------------------------------------------------
def test_the_orchestrator_skips_an_answered_thread(tmp_path, profile, registry):
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "T1.txt").write_text(
        f"Subject: PAN failing\n\n{TICKET}\n-----\n[support]\nWe have replied already.\n",
        encoding="utf-8",
    )
    outcome = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
    ).process("T1")
    assert outcome.outcome == "skipped_already_answered"
    assert outcome.diagnosis is None
    assert not (tmp_path / "sent").exists()


def test_the_orchestrator_still_replies_after_a_partner_follow_up(tmp_path, profile, registry):
    """And it answers the *follow-up*, not the message we already replied to.

    The `From`/`Message-ID` on each chunk are what make that checkable: the
    recipient comes from envelope metadata, and the reply must thread onto the
    partner's latest message rather than under our own.
    """
    from app.storage.state import StateStore

    inbox = tmp_path / "in2"
    inbox.mkdir()
    (inbox / "T2.txt").write_text(
        "From: partner@example.com\nMessage-ID: <first@partner>\n"
        f"Subject: PAN failing\n\n{TICKET}\n"
        "-----\n[support]\nCould you confirm the user code?\n"
        "-----\nFrom: partner@example.com\nMessage-ID: <followup@partner>\n\n"
        f"Still failing. {TICKET}\n",
        encoding="utf-8",
    )
    outcome = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
        send_replies=True,
        state=StateStore(tmp_path / "state.sqlite3"),
    ).process("T2")
    assert outcome.outcome == "sent"
    written = (tmp_path / "sent" / "T2.sent.txt").read_text(encoding="utf-8")
    assert "In-Reply-To: <followup@partner>" in written


# -- internal chatter is not a reply ----------------------------------------
def _msg(sender: str, to: tuple[str, ...], *, outbound: bool, body: str = "text") -> Message:
    return Message(
        message_id=sender, body=body, sender=sender, outbound=outbound, recipients=to
    )


PARTNER = "deep@finchbytes.com"


def test_an_internal_note_does_not_count_as_answering_the_partner():
    """A live thread where a partner had waited a full day was being skipped
    because a colleague asked internally who was handling it."""
    result = check(
        thread(
            _msg(PARTNER, ("onboarding.teamsupport@eko.co.in",), outbound=False),
            _msg(
                "priya.bose@eko.co.in",
                ("priya.mehta@eko.co.in", "kumar.anurag@eko.co.in"),
                outbound=True,
                body="Who is speaking to this partner today?",
            ),
        )
    )
    assert not result.already


def test_a_reply_that_addresses_the_partner_does_count():
    result = check(
        thread(
            _msg(PARTNER, ("eps.support@eko.co.in",), outbound=False),
            _msg("priya.bose@eko.co.in", (PARTNER, "eps@eko.in"), outbound=True),
        )
    )
    assert result.already
    assert "replied to the partner" in result.reason


def test_the_partner_on_cc_is_enough():
    result = check(
        thread(
            _msg(PARTNER, ("eps.support@eko.co.in",), outbound=False),
            _msg("colleague@eko.co.in", ("boss@eko.co.in", PARTNER), outbound=True),
        )
    )
    assert result.already


def test_an_internal_note_after_a_real_reply_does_not_reopen_it():
    result = check(
        thread(
            _msg(PARTNER, ("eps.support@eko.co.in",), outbound=False),
            _msg("a@eko.co.in", (PARTNER,), outbound=True),
            _msg("b@eko.co.in", ("c@eko.co.in",), outbound=True, body="handing over"),
        )
    )
    assert result.already


def test_a_reply_before_the_partners_latest_message_does_not_count():
    """Answering yesterday does not answer what they asked today."""
    result = check(
        thread(
            _msg(PARTNER, ("eps.support@eko.co.in",), outbound=False),
            _msg("a@eko.co.in", (PARTNER,), outbound=True),
            _msg(PARTNER, ("eps.support@eko.co.in",), outbound=False, body="still failing"),
        )
    )
    assert not result.already


def test_a_thread_with_no_partner_message_is_left_alone():
    result = check(thread(_msg("a@eko.co.in", ("b@eko.co.in",), outbound=True)))
    assert result.already
    assert "no partner message" in result.reason


def test_missing_recipients_are_treated_as_a_real_reply():
    """A provider that cannot report To/Cc must not cause us to draft over
    someone's answer."""
    result = check(
        thread(
            _msg(PARTNER, (), outbound=False),
            _msg("a@eko.co.in", (), outbound=True),
        )
    )
    assert result.already


def test_a_person_answering_closes_the_stale_refusal(tmp_path, profile, registry):
    """A refusal recorded before a person replied must not stay the latest row.

    `skipped_already_answered` is not stored, so until this the refusal stayed
    on the "waiting on a person" list for good -- three such threads on the
    rack on 2026-09-23, each answered by Priya days earlier.
    """
    from app.storage.state import StateStore

    inbox = tmp_path / "in3"
    inbox.mkdir()
    (inbox / "T3.txt").write_text(
        f"Subject: PAN failing\n\n{TICKET}\n-----\n[support]\nWe are on it.\n",
        encoding="utf-8",
    )
    state = StateStore(tmp_path / "state.sqlite3")
    state.record("T3", "d-old", "refused_environment_unknown", detail="environment_unknown")

    outcome = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
        state=state,
    ).process("T3")

    assert outcome.outcome == "skipped_already_answered"
    assert state.history("T3")[-1].outcome == "closed_answered_by_person"
    assert state.already_processed("T3", "d-old").outcome == "refused_environment_unknown"


def test_an_answered_thread_never_seen_before_writes_nothing(tmp_path, profile, registry):
    """Skips stay unstored; only a stale refusal is ever closed."""
    from app.storage.state import StateStore

    inbox = tmp_path / "in4"
    inbox.mkdir()
    (inbox / "T4.txt").write_text(
        f"Subject: PAN failing\n\n{TICKET}\n-----\n[support]\nWe are on it.\n",
        encoding="utf-8",
    )
    state = StateStore(tmp_path / "state.sqlite3")
    Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
        state=state,
    ).process("T4")
    assert state.history("T4") == []
