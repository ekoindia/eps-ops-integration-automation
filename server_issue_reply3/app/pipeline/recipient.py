"""Who a reply is addressed to, decided from envelope metadata alone.

**This module never reads a message body, an attachment, a subject, or anything
an LLM produced.** That is the single property it exists to hold, and it is the
one that stops a partner -- or anyone who can get a mail onto the thread --
from choosing where our answer goes by writing an address into the text. A
support mail routinely contains other people's addresses: a forwarded chain, a
signature block, an `invalid_params` payload with a customer's email in it. Any
of those, read as a recipient, sends a diagnosis of one partner's request to
somebody unrelated -- and under direct send there is no human between that
mistake and the delivery.

So the recipient is the ``From`` of the latest inbound message, and the reply is
threaded on that message's ``Message-ID``. Both come from headers the provider
parsed; neither is derived from content. ``tests/unit/test_send_boundary.py``
reads this module's AST and fails the build if it so much as names ``body``,
``attachments`` or ``text``.

Since 2026-09-15 the reply is a **reply-all**: the sender stays in ``To`` and
the other people already on that message join it in ``Cc``. The rule above is
what makes that safe to do at all -- the Cc list is the ``To`` and ``Cc``
*headers* of the same message, parsed by the provider, and never an address
found in text. Every filter the ``To`` address passes is applied to each Cc
address too, plus two more: our own people are dropped (they are on the thread
already, and mailing the support mailbox its own answer is how a loop starts)
and the ``To`` address itself is dropped, so nobody is addressed twice.

The Cc list also fails closed *on its own*. It is an addition to a reply that
was already correct without it, so anything unexpected -- an address that does
not parse, a list longer than :data:`MAX_CC` -- drops the Cc and sends the
reply to the sender rather than withholding an answer or mailing a crowd.

**Everything here fails closed.** A thread whose recipient cannot be
established is not sent to, and the specific reason is recorded -- "no inbound
message" and "two addresses in one From" need different fixes, and a single
"could not determine recipient" would tell an operator neither.

There is still deliberately no forwarding, no ``Bcc`` and no ``Reply-To``.
``Reply-To`` in particular looks like the correct header to honour and is not:
it is attacker-controlled in exactly the way the body is, and honouring it
means a mail can redirect our reply away from its own sender. A reply-all
changes who is copied; it does not change where the answer goes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from email.utils import getaddresses
from enum import StrEnum

from app.domain.identity import is_our_domain
from app.domain.models import Thread
from app.emailing.mime import address_of

#: Deliberately stricter than RFC 5322, which permits quoted local parts and
#: comments that no partner has ever sent and that no support mailbox needs. A
#: rejected address costs one unsent reply; a malformed one accepted costs a
#: send whose destination nobody can reconstruct.
_ADDRESS = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

#: Local parts that exist to refuse mail. Replying to one is at best noise and
#: at worst a loop -- a bounce notice answered with a diagnosis, which bounces.
_UNREPLYABLE = (
    "noreply",
    "no-reply",
    "donotreply",
    "do-not-reply",
    "mailer-daemon",
    "postmaster",
    "bounce",
    "bounces",
)


def is_unreplyable(address: str) -> bool:
    """An address that exists to refuse mail: a bounce, a no-reply, a postmaster."""
    local, _, _ = (address or "").strip().lower().partition("@")
    return local in _UNREPLYABLE


#: The most addresses a reply may copy. A support thread carries a handful of
#: people; a number far past that means the mail reached a distribution list or
#: a forwarded chain accumulated everyone it ever touched, and an unattended
#: diagnosis should not be the thing that discovers which. Past this the Cc is
#: dropped whole rather than truncated -- copying an arbitrary twenty of a
#: hundred people is a worse answer than copying none and is harder to explain.
MAX_CC = 20


class RecipientOutcome(StrEnum):
    RESOLVED = "RESOLVED"
    #: No inbound message carrying a usable ``From`` at all.
    NO_INBOUND_SENDER = "NO_INBOUND_SENDER"
    #: An inbound message, but no ``Message-ID`` to thread the reply onto.
    NO_MESSAGE_ID = "NO_MESSAGE_ID"
    #: More than one address in the ``From`` we would answer.
    AMBIGUOUS_SENDER = "AMBIGUOUS_SENDER"
    #: Present, and not an address.
    MALFORMED_ADDRESS = "MALFORMED_ADDRESS"
    #: An address that exists to refuse mail, or one of our own.
    UNREPLYABLE_ADDRESS = "UNREPLYABLE_ADDRESS"
    #: The thread we were handed is not the thread we read.
    THREAD_MISMATCH = "THREAD_MISMATCH"


@dataclass(frozen=True, slots=True)
class RecipientDecision:
    outcome: RecipientOutcome
    address: str = ""
    #: The other people already on the message being answered, deduplicated
    #: against :attr:`address` and filtered exactly as it was. Empty is a
    #: perfectly good value: a two-party thread has nobody else to copy.
    cc: tuple[str, ...] = ()
    in_reply_to: str = ""
    thread_id: str = ""
    #: The provider's id for the message being answered. Audit only -- it is
    #: what makes "which mail was this a reply to?" answerable a month later.
    source_message_id: str = ""
    detail: str = ""

    @property
    def resolved(self) -> bool:
        """True only when all three of address, Message-ID and thread are held."""
        return (
            self.outcome is RecipientOutcome.RESOLVED
            and bool(self.address)
            and bool(self.in_reply_to)
            and bool(self.thread_id)
        )


def for_thread(thread: Thread, expected_thread_id: str) -> RecipientDecision:
    """The one address this thread's reply may be sent to.

    ``expected_thread_id`` is the id the pipeline was asked to process, passed
    in rather than taken from ``thread`` so the two can be *compared*. They
    diverging means the provider answered a different question from the one it
    was asked, and a reply built from one thread's evidence and delivered onto
    another's is the worst outcome available here.
    """
    if expected_thread_id and thread.thread_id and thread.thread_id != expected_thread_id:
        return RecipientDecision(
            RecipientOutcome.THREAD_MISMATCH,
            detail=(
                f"asked for thread {expected_thread_id} and read thread {thread.thread_id}"
            ),
        )
    thread_id = thread.thread_id or expected_thread_id

    message = _latest_inbound(thread)
    if message is None:
        return RecipientDecision(
            RecipientOutcome.NO_INBOUND_SENDER,
            thread_id=thread_id,
            detail="no inbound message on this thread carries a From header",
        )

    # `getaddresses`, not `address_of`: the question here is *how many*
    # addresses the header holds, and a parser that returns the first one
    # cannot answer it. A From with two addresses is rare and legal, and
    # picking either is a guess about who asked the question.
    addresses = [addr for _name, addr in getaddresses([message.sender]) if addr]
    if len(addresses) > 1:
        return RecipientDecision(
            RecipientOutcome.AMBIGUOUS_SENDER,
            thread_id=thread_id,
            source_message_id=message.message_id,
            detail=f"the From header of the message we would answer holds {len(addresses)} addresses",
        )

    address = address_of(message.sender)
    if not address:
        return RecipientDecision(
            RecipientOutcome.NO_INBOUND_SENDER,
            thread_id=thread_id,
            source_message_id=message.message_id,
            detail="the From header of the latest inbound message holds no address",
        )
    if not _ADDRESS.match(address):
        return RecipientDecision(
            RecipientOutcome.MALFORMED_ADDRESS,
            thread_id=thread_id,
            source_message_id=message.message_id,
            # The address itself is not printed: the run log is read by more
            # people and kept longer than the reply, and a partner address is
            # one of the things it deliberately does not carry.
            detail="the sender address does not parse as an address",
        )

    local, _, domain = address.partition("@")
    if local in _UNREPLYABLE:
        return RecipientDecision(
            RecipientOutcome.UNREPLYABLE_ADDRESS,
            thread_id=thread_id,
            source_message_id=message.message_id,
            detail=f"the sender is a {local!r} address, which exists to refuse mail",
        )
    if is_our_domain(domain) and not message.relayed:
        # Belt and braces: `Message.outbound` should already have excluded this
        # message, and if it did not then the thread has no partner on it and
        # the reply would be addressed to ourselves.
        #
        # The one exception is a colleague's relay (`app.pipeline.relay`):
        # owner decision 2026-10-07, a forwarded partner mail is answered with
        # a reply-all, so the colleague is in To and the partner -- when they
        # were on it -- in Cc. `relayed` is set only by `mark_relays`, which
        # never marks the support mailbox's own messages.
        return RecipientDecision(
            RecipientOutcome.UNREPLYABLE_ADDRESS,
            thread_id=thread_id,
            source_message_id=message.message_id,
            detail="the latest inbound message came from inside the company",
        )

    if not message.rfc822_id:
        # Deliberately checked *after* the address: an operator reading
        # "no Message-ID" wants to know the sender was otherwise fine, and a
        # thread failing both should report the harder problem.
        return RecipientDecision(
            RecipientOutcome.NO_MESSAGE_ID,
            address=address,
            thread_id=thread_id,
            source_message_id=message.message_id,
            detail=(
                "the message we would answer carries no Message-ID, so the reply "
                "could not be threaded onto it"
            ),
        )

    return RecipientDecision(
        RecipientOutcome.RESOLVED,
        address=address,
        cc=_with_forwarded_partner(_cc_for(message, address), message, address),
        in_reply_to=message.rfc822_id,
        thread_id=thread_id,
        source_message_id=message.message_id,
    )


def _cc_for(message, to_address: str) -> tuple[str, ...]:
    """Everyone else already on the message we are answering.

    The source is ``Message.recipients`` -- the ``To`` and ``Cc`` headers of
    that one message, as the provider parsed them. Not the union over the
    thread: a reply-all copies the people on the mail being replied to, and
    accumulating every address the conversation ever carried would mail
    somebody who was dropped from it three messages ago, which is the opposite
    of what dropping them meant.

    Nothing here can fail the send. Every rejection removes one address and
    leaves the rest, because the Cc is an addition to a reply that was already
    correct: refusing to answer a partner because a colleague's address in the
    Cc line was malformed would trade a real answer for a cosmetic one.
    """
    seen = {to_address}
    copied: list[str] = []
    for value in message.recipients:
        candidate = value.strip().lower()
        if candidate in seen:
            # Covers both halves of the dedup requirement at once: the To
            # address is seeded above, and each address seen bars its repeats.
            continue
        seen.add(candidate)
        if not _ADDRESS.match(candidate):
            continue
        local, _, domain = candidate.partition("@")
        if local in _UNREPLYABLE:
            continue
        if is_our_domain(domain):
            # Us. The support mailbox is on every one of these threads by
            # definition, and copying it on our own reply puts our answer back
            # into the inbox this pipeline reads its work from.
            continue
        copied.append(candidate)

    if len(copied) > MAX_CC:
        # Fail closed on the addition, not on the reply. The partner still gets
        # their answer; the list that looked like a mailing list gets nobody.
        return ()
    return tuple(copied)


def _with_forwarded_partner(cc: tuple[str, ...], message, to_address: str) -> tuple[str, ...]:
    """The forwarded partner, copied when the forward did not already include them.

    Owner decision 2026-10-07: a colleague who forwards a partner's mail only to
    support still gets a reply-all, **and** the partner is copied. The address is
    `Message.relayed_for`, which `relay.mark_relays` read from the forwarded
    block's own `From:` header -- this module still reads no body. It meets every
    filter a Cc address meets, and one address at most is ever added this way.
    """
    candidate = (getattr(message, "relayed_for", "") or "").strip().lower()
    if not candidate or not message.relayed or candidate in cc or candidate == to_address:
        return cc
    if not _ADDRESS.match(candidate):
        return cc
    local, _, domain = candidate.partition("@")
    if local in _UNREPLYABLE or is_our_domain(domain):
        return cc
    if len(cc) + 1 > MAX_CC:
        return cc
    return (*cc, candidate)


def _latest_inbound(thread: Thread):
    """The last message the partner wrote, or ``None``.

    The *latest*, not the first: a thread's opening message may be months old
    and from somebody who has since left, while the reply belongs under the
    question actually being asked. A draft sitting on the thread is skipped --
    ``is_draft`` messages are ours, unsent, and answering one would thread our
    reply under our own unsent text.
    """
    for message in reversed(thread.messages):
        if message.outbound or message.is_draft:
            continue
        if message.sender:
            return message
    return None
