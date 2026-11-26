"""Build the two MIME messages, create them as drafts, and -- when gated on -- send them.

Owner decision 2026-08-05 reversed INV-1: these mails are sent rather than left for a human to
read and press Send.  ``ALLOW_EMAIL_SEND`` switches between the two behaviours and defaults to off,
so with the gate unset this file behaves exactly as it did before.

**Create, then send, always in that order.**  ``send`` here means ``drafts.send`` on a draft this
builder just created, never a direct ``messages.send``.  The draft is the recoverable artifact: if
the process dies between creating and sending, the mail is in the mailbox, findable by the id the
caller recorded, and either a resume or a human can finish it.  ``messages.send`` would leave
nothing to inspect -- after a timeout you cannot tell whether a partner received live credentials.

Two MIME details that are easy to get wrong and hard to notice:

**UTF-8 must be declared, not assumed.**  The credential email contains 🔗 🔑 🧪 📧.  Python's
``MIMEText`` defaults to us-ascii and will raise, or silently mangle, without an explicit charset.
A partner receiving ``ð`` instead of 🔑 is a support ticket.

**Threading needs headers *and* ``threadId``.**  Gmail threads on ``threadId``; every other client
threads on ``In-Reply-To``/``References``.  Setting only one means the reply looks correctly
threaded to us and orphaned to the onboarding team.
"""

from __future__ import annotations

import base64
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import getaddresses
from typing import Final

from ..config import Config
from ..errors import ConfigError, QuarantineError
from ..logging_setup import get_logger
from ..models import ReplyPlan
from .ports import GmailPort

log = get_logger(__name__)

CHARSET: Final = "utf-8"


def require_credentials_mailbox(
    mailbox: str, sender: str, *, csp_code: str | None = None
) -> None:
    """Refuse unless the mailbox about to build the credential mail IS ``CREDENTIALS_SENDER``.

    Since 2026-10-12 the credential mail is created and sent from its own mailbox
    (``do.not.reply@eko.co.in``) with that mailbox's own token. ``mailbox`` is what Gmail says the
    token belongs to (``getProfile``), never a config value -- so a token minted by signing in as
    the wrong account, or a credentials token path pointing at eps.support's file, stops here
    instead of mailing a partner from an address nobody chose.

    ``ConfigError``, like the gates: permanently non-retryable, and the pipeline answers it with
    ``BLOCKED`` -- a person has to fix the token, and no retry can do that for them.
    """
    if mailbox.strip().lower() != sender.strip().lower():
        raise ConfigError(
            f"refusing to build the credential mail: CREDENTIALS_SENDER is {sender}, but the "
            f"mailbox about to send it is {mailbox}. Mint the credential mailbox's token "
            "signed in as CREDENTIALS_SENDER ('python bin/build_gmail_token.py "
            "--credentials-sender'); nothing was created or sent.",
            csp_code=csp_code,
        )


def _addressed_to_exactly(raw: str, to: str, *, csp_code: str | None) -> None:
    """The built credential mail goes to one address, and it is ``to`` (M6).

    Read back out of the encoded MIME -- the artifact Gmail will be handed -- rather than out
    of the variable it was built from. `verify_rendered_credentials` compares the recipient
    against an "expected" recipient, but its only production caller passes the same variable
    as both, so that check could not fire. This one can: a `to` carrying a comma, or anything
    else that encodes as zero or two recipients, stops the mail instead of sending live
    credentials to a second person.
    """
    parsed = message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)
    addresses = [addr for _, addr in getaddresses([str(parsed.get("To", ""))]) if addr]
    if len(addresses) != 1 or addresses[0].lower() != to.strip().lower():
        raise QuarantineError(
            "the credential mail is not addressed to exactly the intended recipient "
            f"({len(addresses)} address(es) in its To header); refusing to create it",
            csp_code=csp_code,
        )

class DraftBuilder:
    """Creates the two mails as drafts, and sends them when ``ALLOW_EMAIL_SEND`` is on."""

    def __init__(self, port: GmailPort, from_address: str, cfg: Config) -> None:
        self._port = port
        # The address of the mailbox `port` is signed in to. Each builder is bound to ONE mailbox:
        # the credential mail's builder to CREDENTIALS_SENDER, the reply-all's to GMAIL_ACCOUNT.
        self._from = from_address
        # The config is here, rather than a bare bool, so the gate is checked by the same
        # `require_*` method the two provisioning gates use and cannot drift from their behaviour.
        self._cfg = cfg

    @property
    def mailbox(self) -> str:
        """The mailbox this builder creates drafts in and sends from."""
        return self._from

    @property
    def drafts_port(self) -> GmailPort:
        """The port of that mailbox -- what ``pipeline._deliver`` asks whether a draft still exists.

        A draft id only resolves in the mailbox that created it, so asking another mailbox would
        answer 404, which reads as "already sent" and would retire a mail nobody received.
        """
        return self._port

    @property
    def sending(self) -> bool:
        """Whether this builder will send what it creates.  Read by the caller for logging."""
        return self._cfg.email.allow_email_send

    def create_credentials_draft(
        self,
        to: str,
        subject: str,
        text_body: str,
        html_body: str,
        *,
        csp_code: str | None = None,
    ) -> str:
        """Create the partner-facing credential draft.  Returns the draft id.

        This builder must be bound to the ``CREDENTIALS_SENDER`` mailbox -- since 2026-10-12 that is
        ``do.not.reply@eko.co.in``, while the reply-all's builder is bound to ``GMAIL_ACCOUNT``.
        Checked immediately before the draft is created, so neither a draft-only run nor a sending
        one can leave a credential draft in, or send one from, the wrong mailbox.
        """
        require_credentials_mailbox(
            self._from, self._cfg.email.credentials_sender, csp_code=csp_code
        )
        message = EmailMessage()
        message["From"] = self._from
        message["To"] = to
        message["Subject"] = subject
        message.set_content(text_body, subtype="plain", charset=CHARSET)
        # add_alternative makes this multipart/alternative: clients that render HTML use it, and
        # plain-text clients still get a complete, readable message.
        message.add_alternative(html_body, subtype="html", charset=CHARSET)

        raw = encode(message)
        _addressed_to_exactly(raw, to, csp_code=csp_code)
        draft_id = self._port.create_draft(raw)
        log.info(
            "created the credential draft",
            extra={
                "event": "draft_created",
                "kind": "credentials",
                "draft_id": draft_id,
                "from": self._from,
                "will_send": self.sending,
            },
        )
        return draft_id

    def create_reply_all_draft(self, plan: ReplyPlan, body: str) -> str:
        """Create the reply-all draft on the original thread.  Returns the draft id."""
        draft_id = self._port.create_draft(
            encode(build_reply_message(plan, body, self._from)), thread_id=plan.thread_id
        )
        log.info(
            "created the reply-all draft",
            extra={
                "event": "draft_created",
                "kind": "reply_all",
                "draft_id": draft_id,
                "recipients": len(plan.to) + len(plan.cc),
                "will_send": self.sending,
            },
        )
        return draft_id

    def send_created_draft(self, draft_id: str, *, kind: str, csp_code: str | None = None) -> str:
        """Send a draft this builder created.  Returns the sent message id.

        Named for what it can do rather than for the verb: there is no path here that composes and
        sends in one step, and the whole-tree guard in ``test_invariants`` confines the port's
        ``send_draft`` to this file precisely so that stays true.

        ``require_email_send()`` is called here, immediately before the port call and in the same
        function body -- an invariant test asserts that lexical ordering rather than trusting a
        comment.  It raises ``ConfigError``, which is permanently non-retryable, so a retry loop
        cannot grind past a closed gate.

        The caller must have persisted ``draft_id`` before calling this.  That ordering is what
        makes a crash mid-send recoverable instead of a possible double send; see
        ``pipeline._deliver``.
        """
        self._cfg.require_email_send()
        message_id = self._port.send_draft(draft_id)
        log.info(
            "sent the mail",
            extra={
                "event": "mail_sent",
                "kind": kind,
                "draft_id": draft_id,
                "message_id": message_id,
                "csp_code": csp_code,
            },
        )
        return message_id


def build_reply_message(plan: ReplyPlan, body: str, from_address: str) -> EmailMessage:
    """Assemble a correctly-threaded reply-all message.  Pure; creates nothing.

    Split out of :meth:`DraftBuilder.create_reply_all_draft` so Phase 2 can build the same message
    without holding a ``DraftBuilder``. That object takes a ``Config`` and carries
    ``send_created_draft``, so a Phase 2 module holding one would own a route to
    ``GmailPort.send_draft`` -- which is exactly what ``CorpusDraftPort`` narrows away, and what
    INV-9 exists to prevent. Phase 2 builds the message here and hands the encoded string to a port
    whose only method is ``create_draft``.

    The alternative was a second copy of twelve lines of header assembly. Reply-all threading is
    the kind of thing that is subtly wrong in the copy nobody is looking at.
    """
    message = EmailMessage()
    message["From"] = from_address
    message["To"] = ", ".join(plan.to)
    if plan.cc:
        message["Cc"] = ", ".join(plan.cc)
    message["Subject"] = plan.subject
    if plan.in_reply_to:
        message["In-Reply-To"] = plan.in_reply_to
    if plan.references:
        message["References"] = plan.references

    full_body = f"{body.rstrip()}\n\n{plan.quoted_body}" if plan.quoted_body else body
    message.set_content(full_body, subtype="plain", charset=CHARSET)
    return message


def encode(message: EmailMessage) -> str:
    """base64url-encode a MIME message for the Gmail API's ``raw`` field."""
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def decode(raw: str) -> bytes:
    """Inverse of ``encode``.  Used by tests to assert on what would be created."""
    padded = raw + "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(padded)
