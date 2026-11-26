"""The "we have your email and will get back to you" reply (owner request, 2026-10-07).

A partner whose latest email has had no answer -- from the bot or a person --
for a day, and is under three days old, gets one short acknowledgement. These
pin who qualifies, that a person's reply in Gmail counts, that it goes once per
thread, and that an unarmed run sends nothing and uses nothing up.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.apidocs.registry import EndpointRegistry
from app.domain.models import Message, Thread
from app.drafting.holding import BODY, build_holding_reply
from app.emailing.base import AmbiguousSend, SendStatus, SentMessage
from app.llm.base import NullLLMProvider
from app.pipeline.orchestrator import Orchestrator
from app.storage.state import SendState, StateStore
from tests.unit.probe_support import staging_profile

BUNDLE = EndpointRegistry.load("knowledge/eps_bundle.json")
NOW = datetime(2026, 10, 7, 12, 0, tzinfo=UTC)


def _at(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).isoformat()


class Mailbox:
    """Just enough provider: threads by id, and a record of every send."""

    name = "fake"

    def __init__(self, threads: dict[str, Thread], *, fail: Exception | None = None) -> None:
        self.threads = threads
        self.sent: list[dict] = []
        self.fail = fail

    def get_thread(self, thread_id: str) -> Thread:
        return self.threads[thread_id]

    def send_reply(self, thread_id, subject, body, *, to, in_reply_to, cc=()):
        if self.fail is not None:
            raise self.fail
        self.sent.append(
            {"thread": thread_id, "subject": subject, "body": body, "to": to, "cc": list(cc)}
        )
        return SentMessage(SendStatus.SENT, message_id=f"sent-{thread_id}", thread_id=thread_id)


def _partner(message_id: str, hours_ago: float, *, sender: str = "Ravi <ravi@partner.example>"):
    return Message(
        message_id,
        rfc822_id=f"<{message_id}@partner.example>",
        sender=sender,
        timestamp=_at(hours_ago),
        body="Our BBPS fetch bill call fails.",
    )


def _ours(message_id: str, hours_ago: float, *, draft: bool = False):
    return Message(
        message_id,
        sender="Priya <priya.mehta@eko.co.in>",
        timestamp=_at(hours_ago),
        body="Looking into it.",
        outbound=True,
        is_draft=draft,
    )


def _setup(tmp_path, threads: dict[str, Thread], *, armed: bool, decided=True, fail=None):
    store = StateStore(tmp_path / "state.sqlite3")
    for thread_id, thread in threads.items():
        partner = [m for m in thread.messages if not m.outbound]
        store.record_inbox_thread(
            thread_id, first_message_at=thread.messages[0].timestamp, from_approval_sender=False
        )
        store.record_inbox_messages(thread_id, [(m.message_id, m.timestamp) for m in partner])
        if decided:
            store.record(thread_id, "d1", "refused_environment_unknown", detail="")
    mailbox = Mailbox(threads, fail=fail)
    orchestrator = Orchestrator(
        provider=mailbox,
        registry=BUNDLE,
        profile=staging_profile(),
        llm=NullLLMProvider(),
        send_replies=armed,
        send_holding_replies=armed,
        state=store,
    )
    return orchestrator, mailbox, store


def _thread(thread_id: str, *messages: Message, subject: str = "BBPS fetch bill failing") -> Thread:
    return Thread(thread_id, messages=messages, subject=subject)


def test_the_wording_is_the_approved_constant():
    reply = build_holding_reply("BBPS fetch bill failing")
    assert reply.subject == "Re: BBPS fetch bill failing"
    assert reply.body == BODY
    assert "We have received your email" in BODY and BODY.endswith("Eko Support Team")
    assert build_holding_reply("Re: x").subject == "Re: x"


def test_a_partner_unanswered_for_a_day_gets_one_holding_reply(tmp_path):
    threads = {"T": _thread("T", _partner("p1", 30))}
    orchestrator, mailbox, store = _setup(tmp_path, threads, armed=True)

    assert orchestrator.holding_replies(NOW) == ["holding reply sent  T"]
    (mail,) = mailbox.sent
    assert mail["to"] == "ravi@partner.example"
    assert mail["subject"] == "Re: BBPS fetch bill failing" and mail["body"] == BODY
    assert store.holding_status_counts() == {str(SendState.SENT): 1}

    # Once per thread, ever -- a second run finds it used.
    assert orchestrator.holding_replies(NOW + timedelta(hours=2)) == []
    assert len(mailbox.sent) == 1


def test_the_window_is_24_to_72_hours(tmp_path):
    threads = {
        "fresh": _thread("fresh", _partner("a", 5)),
        "old": _thread("old", _partner("b", 100)),
        "due": _thread("due", _partner("c", 48)),
    }
    orchestrator, mailbox, _ = _setup(tmp_path, threads, armed=True)
    orchestrator.holding_replies(NOW)
    assert [mail["thread"] for mail in mailbox.sent] == ["due"]


def test_a_reply_from_anybody_on_our_side_counts_but_a_draft_does_not(tmp_path):
    threads = {
        "answered": _thread("answered", _partner("a", 40), _ours("o1", 30)),
        "drafted": _thread("drafted", _partner("b", 40), _ours("o2", 30, draft=True)),
    }
    orchestrator, mailbox, _ = _setup(tmp_path, threads, armed=True)
    orchestrator.holding_replies(NOW)
    assert [mail["thread"] for mail in mailbox.sent] == ["drafted"]


def test_a_follow_up_after_our_reply_restarts_the_clock(tmp_path):
    # We answered, the partner wrote again 30h ago, nobody answered that.
    threads = {"T": _thread("T", _partner("a", 80), _ours("o1", 70), _partner("b", 30))}
    orchestrator, mailbox, _ = _setup(tmp_path, threads, armed=True)
    orchestrator.holding_replies(NOW)
    assert [mail["thread"] for mail in mailbox.sent] == ["T"]


def test_mail_the_pipeline_never_treated_as_a_partner_request_gets_nothing(tmp_path):
    # No decision row and no ops category: a newsletter or an unread chatter.
    threads = {"news": _thread("news", _partner("a", 30), subject="Our October offers")}
    orchestrator, mailbox, _ = _setup(tmp_path, threads, armed=True, decided=False)
    assert orchestrator.holding_replies(NOW) == []
    assert mailbox.sent == []


def test_account_mail_routed_to_staff_is_included(tmp_path):
    threads = {"ip": _thread("ip", _partner("a", 30), subject="IP whitelisting request")}
    orchestrator, mailbox, store = _setup(tmp_path, threads, armed=True, decided=False)
    store.record_category("ip", group="access", topic="IP whitelisting", basis="ops")
    orchestrator.holding_replies(NOW)
    assert [mail["thread"] for mail in mailbox.sent] == ["ip"]


def test_a_bounce_or_no_reply_sender_gets_nothing(tmp_path):
    threads = {"b": _thread("b", _partner("a", 30, sender="mailer-daemon@googlemail.com"))}
    orchestrator, mailbox, _ = _setup(tmp_path, threads, armed=True)
    assert orchestrator.holding_replies(NOW) == []
    assert mailbox.sent == []


def test_unarmed_it_lists_and_uses_nothing_up(tmp_path):
    threads = {"T": _thread("T", _partner("p1", 30))}
    orchestrator, mailbox, store = _setup(tmp_path, threads, armed=False)
    assert orchestrator.holding_replies(NOW) == ["would send holding reply  T"]
    assert mailbox.sent == []
    assert store.holding_status_counts() == {}


def test_an_unconfirmed_send_is_recorded_and_never_retried(tmp_path):
    threads = {"T": _thread("T", _partner("p1", 30))}
    orchestrator, mailbox, store = _setup(
        tmp_path, threads, armed=True, fail=AmbiguousSend("Gmail did not answer")
    )
    assert orchestrator.holding_replies(NOW) == ["holding reply UNCONFIRMED  T"]
    assert store.holding_status_counts() == {str(SendState.AMBIGUOUS): 1}
    mailbox.fail = None
    assert orchestrator.holding_replies(NOW) == []
    assert mailbox.sent == []
