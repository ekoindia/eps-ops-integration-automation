"""Has this thread already been handled by a person?

Two situations mean "leave it alone":

* **a draft already exists** -- someone is part-way through a reply, or an
  earlier run left one. A second draft is noise, and the idempotency store
  cannot catch it: that only knows about drafts this system created, under a
  fingerprint that changes whenever the evidence does.
* **someone replied to the partner** after the partner's latest message.

The second clause has to be about *the partner*, not merely about a colleague
writing on the thread. Support threads carry a lot of internal traffic --
"who is speaking to this partner today?", "approved for credentials", handovers
between teams -- addressed only to people inside the company. Treating those as
a reply is the worst possible mistake here, because the threads that attract the
most internal chatter are the ones nobody has answered yet. A live thread where
a partner had waited a full day, and a colleague had asked internally who was
handling it, was being skipped as "already answered".

So an outbound message counts only when it actually addresses the partner: their
address must appear in its To or Cc.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.models import Message, Thread
from app.emailing.mime import address_of


@dataclass(frozen=True, slots=True)
class Handled:
    already: bool
    reason: str = ""
    #: Provider ids of the *sent* outbound messages that answered the partner
    #: after their latest message. Empty when the thread is handled for any
    #: other reason -- above all an unsent draft.
    #:
    #: Carried because "leave it alone" and "a person answered" are different
    #: claims, and the orchestrator writes `closed_answered_by_person` only on
    #: the second. It used to close on the first: a colleague's half-written
    #: Gmail draft closed a waiting thread, and once the draft was discarded
    #: nothing reopened it -- the evidence was unchanged, so every later run
    #: was `skipped_duplicate`. The caller also subtracts our own automated
    #: sends, which address the partner exactly as a person's reply does.
    replied_by: tuple[str, ...] = ()


def check(thread: Thread, not_answers: frozenset[str] = frozenset()) -> Handled:
    """``not_answers``: ids of our own mails that answer nothing -- the holding
    reply ("we have received your email"). Counting one as an answer skipped
    the thread on every later run, so a partner told "we will get back to
    you" was never got back to (rack, 1a1255a6502d418b, 2026-10-11).
    """
    messages = [
        m
        for m in thread.messages
        if ((m.body or "").strip() or m.attachments) and m.message_id not in not_answers
    ]
    if not messages:
        return Handled(False)

    partners = partner_addresses(messages)
    last_inbound = _last_inbound_index(messages)
    replied = tuple(
        message
        for message in (messages[last_inbound + 1 :] if last_inbound is not None else ())
        if message.outbound
        and not message.is_draft
        and _addresses_partner(message, partners)
    )
    replied_by = tuple(message.message_id for message in replied)

    if any(message.is_draft for message in messages):
        return Handled(True, "a reply draft already exists on this thread", replied_by)

    if last_inbound is None:
        return Handled(True, "no partner message on this thread")

    if replied:
        sender = replied[0].sender or "our team"
        return Handled(
            True, f"already answered — {sender} replied to the partner", replied_by
        )

    return Handled(False)


def partner_addresses(messages: list[Message]) -> set[str]:
    """Everyone outside the company who has written on this thread."""
    return {
        address_of(message.sender)
        for message in messages
        if not message.outbound and message.sender and address_of(message.sender)
    }


def _last_inbound_index(messages: list[Message]) -> int | None:
    for index in range(len(messages) - 1, -1, -1):
        if not messages[index].outbound:
            return index
    return None


def _addresses_partner(message: Message, partners: set[str]) -> bool:
    """Whether this outbound message was actually sent to the partner.

    With no recipients recorded we assume it was: a provider that cannot report
    To/Cc should not cause us to draft over a real reply.
    """
    if not message.recipients:
        return True
    return bool(partners & set(message.recipients))
