"""A thread's subject and the partner's address, for the operator dashboard.

Read off the envelope only -- the parsed ``From`` of an inbound message and the
thread's subject -- never off a body, for the reason `recipient.py` gives: a
support mail carries other people's addresses in forwarded chains and payloads.
"""

from __future__ import annotations

from email.utils import parseaddr

from app.domain.models import Thread


def contact_of(thread: Thread) -> tuple[str, str]:
    """``(subject, partner_email)``; the address is that of the latest inbound mail."""
    email = ""
    for message in reversed(thread.messages):
        if message.outbound or message.is_draft:
            continue
        address = parseaddr(message.sender)[1].strip().lower()
        if "@" in address:
            email = address
            break
    subject = thread.subject.strip()
    # The filesystem provider falls back to the thread id when a sample has no
    # subject; that is not a subject, and showing it twice helps nobody.
    if subject == thread.thread_id:
        subject = ""
    return subject, email
