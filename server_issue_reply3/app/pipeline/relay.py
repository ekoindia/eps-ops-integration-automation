"""Mail an Eko colleague relays to us on a partner's behalf.

Owner decision, 2026-10-07: *if an Eko member forwards the email, we send the
reply-all for that.* Until then every message from an Eko address was "us", so
a thread whose only partner content arrived through a colleague had "no partner
message" and was skipped every run -- with nothing in any log saying a partner
was waiting. Two real cases: Priya wrote to the support mailbox with Trivex
Technologies in To/Cc ("Issue in PAN Advance API"), and forwarded Payvio's mail.

A colleague's message is a **relay** when all of these hold:

* it is from an Eko address that is **not** the support mailbox itself -- the
  mailbox's own messages are our replies (by a person or by this bot) and stay
  answers;
* it is sent, not a draft, and is not one of our `[reply3]` staff notices;
* and either it **forwards a mail written outside Eko**, or it **opens the
  partner's side of the thread** (no partner has written before it) with an
  address outside Eko on its To/Cc.

Everything else from a colleague -- "who is handling this?", a handover, a
reply to the partner after the partner wrote -- is still ours, exactly as
before. With no support address known at all nothing is marked: telling our
own replies apart from a colleague's is the whole safety of this, and without
the mailbox address it cannot be done.

A relay is flipped to inbound, so the evidence reader, the "already answered"
check and the partner lookup all treat it as the question. The recipient module
then answers it with a reply-all: the colleague in To, everyone else on that
message outside Eko (the partner, if they were on it) in Cc.
"""

from __future__ import annotations

import re
from dataclasses import replace

from app.domain.identity import is_our_address, is_our_domain
from app.domain.models import Message, Thread
from app.emailing.base import INTERNAL_NOTICE_TAG
from app.emailing.mime import address_of
from app.evidence.quoting import forwarded_partner, forwards_a_partner

_FORWARD_SUBJECT = re.compile(r"^\s*(?:re\s*:\s*)*(?:fwd?|fw)\s*:", re.IGNORECASE)


def mark_relays(thread: Thread, support_accounts: set[str]) -> Thread:
    """``thread`` with every relayed colleague message turned inbound."""
    support = {a.strip().lower() for a in support_accounts if a and a.strip()}
    if not support:
        return thread
    messages = list(thread.messages)
    changed = False
    partner_has_written = False
    for index, message in enumerate(messages):
        if not message.outbound:
            if message.sender and not is_our_address(message.sender):
                partner_has_written = True
            continue
        if _is_relay(message, support, partner_has_written):
            messages[index] = replace(
                message,
                outbound=False,
                relayed=True,
                relayed_for=(forwarded_partner(message.body or "") or "").lower(),
            )
            changed = True
    return replace(thread, messages=tuple(messages)) if changed else thread


def _is_relay(message: Message, support: set[str], partner_has_written: bool) -> bool:
    if message.is_draft or INTERNAL_NOTICE_TAG in (message.subject or ""):
        return False
    sender = address_of(message.sender or "")
    if not sender or sender in support or not is_our_domain(sender.rpartition("@")[2]):
        return False
    if forwards_a_partner(message.body or ""):
        return True
    if _FORWARD_SUBJECT.match(message.subject or "") and _outside_recipients(message):
        return True
    return not partner_has_written and bool(_outside_recipients(message))


def _outside_recipients(message: Message) -> list[str]:
    return [
        address
        for address in message.recipients
        if "@" in address and not is_our_domain(address.rpartition("@")[2])
    ]
