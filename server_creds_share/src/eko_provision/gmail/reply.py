"""DRAFT_REPLY_ALL: work out who a reply-all actually goes to, and how it threads.

Reply-all looks trivial and is not.  Four things go wrong if you take the headers literally:

1. The original sender must move into ``To`` -- they are who you are answering.
2. Our own address appears in the original ``To`` (that is how we received it).  Left in, the
   draft mails us, and on a thread with an auto-responder that loops.
3. The same person often appears in both ``To`` and ``Cc``, in different casings, sometimes with
   a display name and sometimes bare.  Duplicates must collapse.
4. Threading needs the ``Message-ID`` *header*, not the Gmail API's message id, in both
   ``In-Reply-To`` and ``References`` -- and ``References`` must extend the existing chain rather
   than replace it, or long threads fragment in other clients.
"""

from __future__ import annotations

import re
from email.utils import formataddr, getaddresses, parseaddr
from typing import Final

from ..models import IncomingMessage, ReplyPlan
from .parser import normalise, topmost_block

#: Strips any number of stacked reply markers so the result carries exactly one "Re: ".
_RE_PREFIX: Final = re.compile(r"^\s*(?:(?:re|fwd?|aw|sv|antw)\s*(?:\[\d+\])?\s*:\s*)+", re.I)


def normalise_subject(subject: str) -> str:
    """Return ``subject`` with exactly one ``Re: `` prefix.

    ``Re: Re: Fwd: Request…`` becomes ``Re: Request…``.  Stacking markers is the visible symptom
    of a bot replying to itself, and it makes threads unreadable.
    """
    bare = _RE_PREFIX.sub("", subject or "").strip()
    return f"Re: {bare}" if bare else "Re:"


def build_recipients(
    message: IncomingMessage, self_address: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(to, cc)`` for a reply-all.

    ``to`` is the original sender plus the original ``To``; ``cc`` is the original ``Cc``.  Both
    are de-duplicated case-insensitively on the address alone, and our own address is removed
    from both.  An address already in ``to`` is dropped from ``cc`` -- being in both is how a
    recipient gets two copies.
    """
    self_key = _key(self_address)

    to: list[str] = []
    seen: set[str] = {self_key}

    for candidate in (message.from_addr, *message.to):
        _append_unique(candidate, to, seen)

    cc: list[str] = []
    for candidate in message.cc:
        _append_unique(candidate, cc, seen)

    return tuple(to), tuple(cc)


def build_references(message: IncomingMessage) -> str:
    """Extend the existing ``References`` chain with this message's id.

    Replacing rather than extending is what fragments a long thread in clients that thread on
    ``References`` instead of on Gmail's ``threadId``.
    """
    chain = [part for part in (message.references or "").split() if part]
    if message.rfc822_message_id and message.rfc822_message_id not in chain:
        chain.append(message.rfc822_message_id)
    return " ".join(chain)


def quote_original(message: IncomingMessage) -> str:
    """Build a **one-level** Gmail-style quote of the message being replied to.

    The quote covers only what the last sender actually typed, not the thread behind them.  This
    used to quote ``body_text`` whole, and because every reply embeds the one before it, that meant
    each mail we sent carried the entire history: CSP 43770001's reply-all quoted eleven nested
    turns going back to 12 August, at depth ``>>>>>>>``, including three copies of the partner's
    legal disclaimer and every signature block along the way.  The one sentence we had written sat
    on top of several hundred lines of other people's mail.

    That is not only unprofessional to read.  Re-quoting an entire thread on every reply is how a
    thread grows quadratically, and this mailbox forwards live credentials -- an ``Eko Code`` block
    or a secret key pasted eight turns ago gets copied forward into a mail whose recipient list has
    since grown, which is a disclosure risk we get nothing for.

    ``topmost_block`` is the same cut the parser already uses to read an approval, so the reply
    quotes exactly the text the parser read.  When it comes back empty -- a mail that was nothing
    but quoted history -- this returns ``""`` and ``build_reply_message`` sends our text alone.
    Threading is carried by ``In-Reply-To``/``References``, so no client loses the conversation.
    """
    latest = topmost_block(normalise(message.body_text or ""))
    if not latest.strip():
        return ""

    who = (
        formataddr((message.from_display, message.from_addr))
        if message.from_display
        else message.from_addr
    )
    header = f"On {message.date_header}, {who} wrote:" if message.date_header else f"{who} wrote:"
    quoted = "\n".join(f"> {line}" if line else ">" for line in latest.split("\n"))
    return f"{header}\n{quoted}"


def build_reply_plan(message: IncomingMessage, self_address: str, *, body: str = "") -> ReplyPlan:
    """Assemble everything the draft builder needs for a correctly-threaded reply-all."""
    to, cc = build_recipients(message, self_address)
    return ReplyPlan(
        to=to,
        cc=cc,
        subject=normalise_subject(message.subject),
        thread_id=message.thread_id,
        in_reply_to=message.rfc822_message_id,
        references=build_references(message),
        quoted_body=body or quote_original(message),
    )


def _key(address: str) -> str:
    """The comparison key for an address: the bare address, lower-cased.

    Display names are deliberately excluded -- ``"Priya Mehta" <priya@x>`` and ``priya@x`` are
    the same person and must collapse.
    """
    _, bare = parseaddr(address)
    return (bare or address).strip().lower()


def _append_unique(candidate: str, target: list[str], seen: set[str]) -> None:
    """Append every address in ``candidate`` that has not been seen.

    ``candidate`` may itself be a comma-separated header value, which is why this goes through
    ``getaddresses`` rather than treating it as one address.
    """
    for _display, bare in getaddresses([candidate]):
        if not bare:
            continue
        key = bare.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        target.append(bare.strip())
