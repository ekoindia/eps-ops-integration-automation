"""The email provider contract.

There is **exactly one** outward method, :meth:`EmailProvider.send_reply`, and
that narrowness is the design. Until 2026-09-09 there was none at all and the
pipeline terminated at draft creation; the owner reversed that, so a reply the
deterministic gates approve is now delivered to the partner directly.

What did *not* change is the shape of the guarantee. A capability that exists in
one place can be audited in one place:

* there is no ``send``, ``send_message``, ``forward`` or generic
  ``send_email``, so nothing can address an arbitrary recipient;
* ``send_reply`` takes a ``thread_id`` and an ``in_reply_to`` and cannot be
  used to start a new conversation;
* it copies people (``cc``) but cannot forward: there is no ``Bcc``, no
  ``Resent-*`` and no way to address somebody who was not on the message being
  answered;
* the recipient is a plain string, but the *only* caller derives it from
  :mod:`app.pipeline.recipient`, which reads trusted envelope metadata and
  never message content -- and a static test
  (``tests/unit/test_send_boundary.py``) fails the build if a second caller
  appears, or if any call site reaches it without passing the send gate.

``create_draft`` is gone rather than deprecated. Leaving it would leave two
outbound paths, one of them unguarded, which is the thing the single-path rule
exists to prevent.

**A second outward method, :meth:`EmailProvider.send_internal`, since
2026-10-01.** It is not a reply and it never reaches a partner: it tells our
own staff that a partner got *no* reply, which until then was silent -- a
withheld thread showed on the dashboard and in a log, and nobody was told. What
keeps it from being the generic ``send_email`` the first bullet rules out is
that it cannot address anybody it was not configured with:
:func:`check_internal_recipients` refuses any address outside the configured
staff list, and any address outside our own domain even if it is on that list.
It never takes a partner's ``thread_id``, so it can never land on a partner's
conversation.

**Since 2026-10-06 (owner request) it may reply into a notice chain.** Every
notice about one partner thread goes into one staff email chain instead of a
new mail each time. ``chain_thread_id`` names that chain, and it is only ever
a thread id Gmail handed back for one of *our own* notices. The provider reads
the chain before sending and refuses it (:class:`ChainUnavailable`, before any
send) unless every message in it is a ``[reply3]`` notice or a staff reply
from our own domain -- so a partner conversation can still never be named.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from app.domain.errors import ProviderError
from app.domain.identity import is_our_address, parse_address
from app.domain.models import Attachment, Message, Thread

#: The only domain a staff notice may go to. Checked on every address, after
#: the allowlist, so a typo in `ESCALATION_RECIPIENTS` that names a partner
#: domain is refused rather than obeyed.
STAFF_DOMAIN = "@eko.co.in"

#: The subject tag every staff notice carries. The orchestrator skips any
#: thread whose subject carries it, so a colleague replying to a notice -- which
#: lands in this same inbox -- is never mistaken for a partner ticket.
INTERNAL_NOTICE_TAG = "[reply3]"

#: A header saying the same thing, for a mail filter rather than for us.
INTERNAL_NOTICE_HEADER = "X-Reply3-Notice"


def check_internal_recipients(addresses: Sequence[str], allowed: Sequence[str]) -> None:
    """Refuse a staff notice addressed to anybody but configured staff.

    Raises rather than filters: a notice with one address dropped is a notice
    somebody believes went to them, and a notice to a partner is the one harm
    this method must be unable to do.
    """
    permitted = {address.strip().lower() for address in allowed if address.strip()}
    if not addresses:
        raise ProviderError("a staff notice needs at least one recipient")
    for address in addresses:
        cleaned = address.strip().lower()
        if not cleaned or cleaned not in permitted:
            raise ProviderError(
                f"refusing a staff notice to {address!r}: not in ESCALATION_RECIPIENTS"
            )
        if not cleaned.endswith(STAFF_DOMAIN):
            raise ProviderError(
                f"refusing a staff notice to {address!r}: not an {STAFF_DOMAIN} address"
            )


class ChainUnavailable(ProviderError):
    """The notice chain cannot be replied into; nothing was sent.

    Raised before any send request, so the caller can safely start a new chain
    instead -- the chain was deleted, could not be read, or holds a message
    that is not ours.
    """


def notice_chain_headers(messages: Sequence[Message]) -> tuple[str, str]:
    """``(In-Reply-To, References)`` for a reply into a staff notice chain.

    Refuses (:class:`ChainUnavailable`) a chain that is empty, carries a message
    without the ``[reply3]`` tag, or carries a message from outside our own
    domain. That is what keeps ``chain_thread_id`` from ever naming a partner's
    conversation, whatever value reaches it.
    """
    if not messages:
        raise ChainUnavailable("the notice chain is empty or gone")
    for message in messages:
        if INTERNAL_NOTICE_TAG not in (message.subject or ""):
            raise ChainUnavailable("the chain holds a message that is not a staff notice")
        sender = parse_address(message.sender or "") or ""
        if not (message.outbound or is_our_address(sender)):
            raise ChainUnavailable("the chain holds a message from outside Eko")
    ids = [m.rfc822_id for m in messages if m.rfc822_id]
    if not ids:
        raise ChainUnavailable("no message in the chain has a Message-ID to reply to")
    return ids[-1], " ".join(ids[-20:])


class SendStatus(StrEnum):
    """What the provider actually told us.

    ``AMBIGUOUS`` is the one that matters. A timeout, a dropped connection or a
    5xx after the request was accepted all leave the same question: did Gmail
    take it? Sending is irreversible, so that question is answered by refusing
    to guess -- the state is recorded as ambiguous, the thread is never retried
    automatically, and a human decides.
    """

    SENT = "SENT"
    FAILED = "FAILED"
    AMBIGUOUS = "AMBIGUOUS"


@dataclass(frozen=True, slots=True)
class SentMessage:
    """The provider's receipt for one reply.

    ``status`` is the provider's own word, never an inference. Nothing may
    report a successful send unless this says :attr:`SendStatus.SENT` and the
    provider named the message it created.
    """

    status: SendStatus
    #: The provider's id for the message it created. Empty unless SENT.
    message_id: str = ""
    #: The thread the message was placed on, as the provider reports it.
    thread_id: str = ""
    #: Operator-facing detail. Never the reply body, never a credential.
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status is SendStatus.SENT and bool(self.message_id)


class AmbiguousSend(Exception):
    """The request may or may not have been delivered.

    Raised instead of returned so it cannot be mistaken for a failure by a
    caller that only checks :attr:`SentMessage.ok`. A failure is safe to retry;
    this is not, and the two must not share a code path.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class EmailProvider(ABC):
    """Read threads, read attachments, reply on a thread. Nothing else."""

    name: str = "provider"

    @abstractmethod
    def list_thread_ids(self, query: str, limit: int) -> list[str]:
        """Thread ids worth processing, newest first."""

    @abstractmethod
    def get_thread(self, thread_id: str) -> Thread:
        """A complete thread, oldest message first."""

    @abstractmethod
    def get_messages(self, thread_id: str) -> list[Message]:
        """The messages of a thread, oldest first."""

    @abstractmethod
    def get_attachment(self, message_id: str, attachment: Attachment) -> bytes | None:
        """Raw bytes for an attachment, or ``None`` if it cannot be fetched."""

    @abstractmethod
    def send_reply(
        self,
        thread_id: str,
        subject: str,
        body: str,
        *,
        to: str,
        in_reply_to: str,
        cc: Sequence[str] = (),
    ) -> SentMessage:
        """Send one reply-all, on this thread, to this recipient and copies.

        ``to`` and ``in_reply_to`` are required and keyword-only past ``body``
        -- an empty one is a bug, not a default, and a positional recipient is
        one transposition away from mailing the subject line.

        ``cc`` is the one argument with a default, and deliberately: it is an
        addition to a reply that is correct without it, so a caller that omits
        it sends to the partner alone rather than failing. It is still not free
        to hold anything -- like ``to``, it may only carry addresses
        :mod:`app.pipeline.recipient` derived from envelope headers.

        ``in_reply_to`` is the RFC-822 ``Message-ID`` of the message being
        answered. Gmail needs ``In-Reply-To`` and ``References``, alongside a
        matching subject, for the sent message to land *in* the conversation
        rather than beside it -- and a reply that starts its own thread reads to
        the partner as a mail out of nowhere.

        Raises :class:`AmbiguousSend` when the outcome cannot be established,
        and :class:`~app.domain.errors.ProviderError` when the provider
        explicitly refused. Never returns a value implying success it was not
        told about.
        """

    def send_internal(
        self,
        subject: str,
        body: str,
        *,
        to: str,
        cc: Sequence[str] = (),
        chain_thread_id: str = "",
    ) -> SentMessage:
        """Send one staff notice, never to a partner.

        A new message when ``chain_thread_id`` is empty; otherwise a reply at
        the end of that staff notice chain, after :func:`notice_chain_headers`
        has checked the chain is ours.

        Not abstract, and refusing by default: a provider written for a test
        must not gain a way out of the process because somebody forgot to
        override it. Gmail and the filesystem provider implement it, and both
        call :func:`check_internal_recipients` before anything else.
        """
        raise ProviderError(f"the {self.name} provider cannot send staff notices")
